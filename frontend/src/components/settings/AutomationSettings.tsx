import { useEffect, useMemo, useState } from 'react';
import { Checkbox } from 'primereact/checkbox';
import { Dropdown } from 'primereact/dropdown';
import { InputNumber } from 'primereact/inputnumber';
import { InputText } from 'primereact/inputtext';
import { Tag } from 'primereact/tag';
import { api } from '../../api/client';
import { SettingsCard, useSettingsForm } from './settingsForm';

export function AutomationSettings() {
  const { form, setForm, lockReason } = useSettingsForm();
  const autoMergeLockReason = lockReason('release_auto_merge_enabled');
  const [implementationSkills, setImplementationSkills] = useState<{ label: string; value: string }[]>([]);

  useEffect(() => {
    if (typeof api.getSuperpowersSkills !== 'function') return;
    api
      .getSuperpowersSkills()
      .then((skills) =>
        setImplementationSkills(
          skills
            .filter((skill) => skill.phase === 'IMPLEMENTATION' || skill.phase === 'ANY')
            .map((skill) => ({ label: skill.name, value: skill.id })),
        ),
      )
      .catch(() => setImplementationSkills([]));
  }, []);

  const defaultSkillOptions = useMemo(() => {
    const current = form.automation_default_skill || 'test-driven-development';
    const options = [{ label: 'Kein Skill', value: 'none' }, ...implementationSkills];
    if (!options.some((o) => o.value === current)) options.push({ label: current, value: current });
    return options;
  }, [implementationSkills, form.automation_default_skill]);

  return (
    <>
      <SettingsCard title="Automatiklauf">
        <div>
          <label htmlFor="automation_run_timeout_minutes" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            KI-Umsetzung: Zeitlimit pro Lauf (Minuten)
          </label>
          <InputNumber
            inputId="automation_run_timeout_minutes"
            value={form.automation_run_timeout_minutes ?? 20}
            onValueChange={(e) => setForm((prev) => ({ ...prev, automation_run_timeout_minutes: e.value ?? 20 }))}
            min={5}
            max={120}
            step={5}
            style={{ width: '100%' }}
            inputStyle={{ width: '100%' }}
          />
          <small className="text-600">
            Gilt für Automatikläufe, Läufe aus dem Dialog „Mit KI umsetzen“ (Umsetzung/Nachbesserung) und den
            KI-Abgleich mit dem Zielbranch.
          </small>
        </div>
        <div className="flex align-items-start gap-2">
          <Checkbox
            inputId="automation_timeout_completion_enabled"
            checked={form.automation_timeout_completion_enabled ?? true}
            onChange={(e) => setForm((prev) => ({ ...prev, automation_timeout_completion_enabled: Boolean(e.checked) }))}
          />
          <label htmlFor="automation_timeout_completion_enabled" style={{ fontSize: '0.85rem' }}>
            <strong>Automatiklauf: Abschlusslauf nach Zeitüberschreitung</strong>
            <br />
            Liegen beim Zeitlimit Änderungen im Task-Worktree vor, startet einmal pro Automatiklauf ein Folgeversuch im selben Worktree.
          </label>
        </div>
        <div>
          <label htmlFor="ai_cli_idle_exit_seconds" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            KI-Lauf: Abbruch bei Leerlauf (Sekunden, 0 = aus)
          </label>
          <InputNumber
            inputId="ai_cli_idle_exit_seconds"
            value={form.ai_cli_idle_exit_seconds ?? 90}
            onValueChange={(e) => setForm((prev) => ({ ...prev, ai_cli_idle_exit_seconds: e.value ?? 90 }))}
            min={0}
            max={3600}
            step={30}
            style={{ width: '100%' }}
            inputStyle={{ width: '100%' }}
          />
          <small className="text-600">Der Worker beendet eine CLI, die so lange nichts mehr tut: keine Ausgabe, keine Rechenzeit, keine Dateiänderung. Das fängt CLIs ab, die nach getaner Arbeit hängen bleiben. Das Ergebnis bleibt erhalten.</small>
        </div>
        <div>
          <label htmlFor="maintenance_reminder_hours" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            Wartung: Erinnerung nach (Stunden, 0 = aus)
          </label>
          <InputNumber
            inputId="maintenance_reminder_hours"
            value={form.maintenance_reminder_hours ?? 4}
            onValueChange={(e) => setForm((prev) => ({ ...prev, maintenance_reminder_hours: e.value ?? 4 }))}
            min={0}
            max={720}
            style={{ width: '100%' }}
            inputStyle={{ width: '100%' }}
          />
          <small className="text-600">Eine Benachrichtigung, wenn die Wartung so lange an ist. Beendet wird sie nur von Hand.</small>
        </div>
        <div data-testid="automation-default-skill">
          <label htmlFor="automation_default_skill" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            Standard-Skill für Automatikläufe
          </label>
          <Dropdown
            inputId="automation_default_skill"
            value={form.automation_default_skill || 'test-driven-development'}
            options={defaultSkillOptions}
            optionLabel="label"
            optionValue="value"
            onChange={(e) => setForm((prev) => ({ ...prev, automation_default_skill: String(e.value || 'none') }))}
            style={{ width: '100%' }}
          />
          <small className="text-600">Gilt, wenn am Task kein Skill gesetzt ist (nicht für Prüfaufgaben). Der Task selbst bleibt unverändert.</small>
        </div>
        <div className="flex align-items-start gap-2">
          <Checkbox
            inputId="automation_auto_sync_enabled"
            checked={form.automation_auto_sync_enabled ?? true}
            onChange={(e) => setForm((prev) => ({ ...prev, automation_auto_sync_enabled: Boolean(e.checked) }))}
          />
          <label htmlFor="automation_auto_sync_enabled" style={{ fontSize: '0.85rem' }}>
            <strong>Automatiklauf: vor dem Freigeben mit dem Zielbranch abgleichen</strong>
            <br />
            Liegt der Task-Zweig hinter dem Zielbranch, startet der Automatiklauf „Mit main abgleichen“ – lokal im
            Worktree. Gelingt der Abgleich nicht, hält er vor dem Freigeben an.
          </label>
        </div>
      </SettingsCard>

      <SettingsCard title="Testnachweis und Zwischenfälle">
        <div className="flex align-items-start gap-2">
          <Checkbox
            inputId="automation_require_test_evidence"
            checked={form.automation_require_test_evidence ?? true}
            onChange={(e) => setForm((prev) => ({ ...prev, automation_require_test_evidence: Boolean(e.checked) }))}
          />
          <label htmlFor="automation_require_test_evidence" style={{ fontSize: '0.85rem' }}>
            <strong>Automatiklauf: ohne Testnachweis vor dem Freigeben anhalten</strong>
            <br />
            Meldet die KI kein Testergebnis, legt der Automatiklauf keinen Pull-Request an, sondern fragt nach.
          </label>
        </div>
        <div>
          <label htmlFor="automation_halt_all_incidents" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            Automatiklauf hält bei Zwischenfällen
          </label>
          <Dropdown
            inputId="automation_halt_all_incidents"
            value={form.automation_halt_all_incidents ?? false}
            options={[{ label: 'nur schwere (Standard)', value: false }, { label: 'alle', value: true }]}
            onChange={(e) => setForm((prev) => ({ ...prev, automation_halt_all_incidents: e.value }))}
            style={{ width: '100%' }}
          />
        </div>
        <div className="flex align-items-start gap-2">
          <Checkbox
            inputId="merge_require_verify_evidence"
            checked={form.merge_require_verify_evidence ?? true}
            onChange={(e) => setForm((prev) => ({ ...prev, merge_require_verify_evidence: Boolean(e.checked) }))}
          />
          <label htmlFor="merge_require_verify_evidence" style={{ fontSize: '0.85rem' }}>
            <strong>Repos ohne CI: Merge nur mit bestandenem Prüflauf</strong>
            <br />
            Meldet Forgejo für einen Pull-Request keine CI-Prüfung, führt der Worker die Prüfbefehle des Projekts im
            Worktree aus. Ohne grünen Prüflauf hält der Merge an (bewusste Ausnahme mit Begründung möglich, nicht bei
            Release-Tasks).
          </label>
        </div>
        <div>
          <label htmlFor="verify_run_timeout_minutes" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            Prüflauf ohne CI: Zeitlimit (Minuten)
          </label>
          <InputNumber
            inputId="verify_run_timeout_minutes"
            value={form.verify_run_timeout_minutes ?? 20}
            onValueChange={(e) => setForm((prev) => ({ ...prev, verify_run_timeout_minutes: e.value ?? 20 }))}
            min={2}
            max={120}
            step={5}
            style={{ width: '100%' }}
            inputStyle={{ width: '100%' }}
          />
          <small className="text-600">So lange dürfen die Prüfbefehle eines Projekts im Worktree höchstens laufen.</small>
        </div>
        <div>
          <label htmlFor="verify_run_wait_minutes" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            Prüflauf ohne CI: Höchste Wartezeit (Minuten)
          </label>
          <InputNumber
            inputId="verify_run_wait_minutes"
            value={form.verify_run_wait_minutes ?? 180}
            onValueChange={(e) => setForm((prev) => ({ ...prev, verify_run_wait_minutes: e.value ?? 180 }))}
            min={5}
            max={1440}
            step={5}
            style={{ width: '100%' }}
            inputStyle={{ width: '100%' }}
          />
          <small className="text-600">
            Beginnt ein Prüflauf in dieser Zeit nicht, zum Beispiel weil sein Worker nicht erreichbar ist, endet er als
            fehlgeschlagen.
          </small>
        </div>
      </SettingsCard>

      <SettingsCard title="Merge und CI">
        <div className="flex align-items-start gap-2">
          <Checkbox
            inputId="release_auto_merge_enabled"
            checked={autoMergeLockReason ? false : (form.release_auto_merge_enabled ?? true)}
            disabled={Boolean(autoMergeLockReason)}
            onChange={(e) => setForm((prev) => ({ ...prev, release_auto_merge_enabled: Boolean(e.checked) }))}
          />
          <label htmlFor="release_auto_merge_enabled" style={{ fontSize: '0.85rem' }}>
            <span className="inline-flex flex-wrap align-items-center gap-2">
              <strong>Automatischen Merge im Release-Lauf erlauben</strong>
              {autoMergeLockReason && <Tag icon="pi pi-lock" value={autoMergeLockReason} severity="warning" />}
            </span>
            <br />
            Ist diese Einstellung aus, bietet der Release-Automatiklauf die Merge-Regel „Automatisch nach grüner CI“
            nicht an und behandelt auch laufende Läufe wie „Manuelle Prüfung“ (Halt vor „PR mergen“).
          </label>
        </div>
        <div>
          <label htmlFor="automation_ci_wait_minutes" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            Automatiklauf: Wartezeit auf die CI-Prüfung (Minuten)
          </label>
          <InputNumber
            inputId="automation_ci_wait_minutes"
            value={form.automation_ci_wait_minutes ?? 30}
            onValueChange={(e) => setForm((prev) => ({ ...prev, automation_ci_wait_minutes: e.value ?? 30 }))}
            min={1}
            max={240}
            step={5}
            style={{ width: '100%' }}
            inputStyle={{ width: '100%' }}
          />
          <small className="text-600">Ist die CI-Prüfung des Pull-Requests danach noch nicht fertig, hält der Automatiklauf an und nennt den Grund.</small>
        </div>
        <div>
          <label htmlFor="ci_runner_wait_minutes" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            CI: Hinweis, wenn ein Job auf einen Runner wartet, nach (Minuten)
          </label>
          <InputNumber
            inputId="ci_runner_wait_minutes"
            value={form.ci_runner_wait_minutes ?? 15}
            onValueChange={(e) => setForm((prev) => ({ ...prev, ci_runner_wait_minutes: e.value ?? 15 }))}
            min={1}
            max={240}
            step={5}
            style={{ width: '100%' }}
            inputStyle={{ width: '100%' }}
          />
          <small className="text-600">Danach zeigen Automatiklauf, Releaseplan und Teststage den wartenden Job, etwa weil der Rechner mit dem Runner schläft.</small>
        </div>
        <div>
          <label htmlFor="forgejo_mergeable_wait_seconds" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            „PR mergen“: Wartezeit auf Forgejo-Merge-Prüfung (Sekunden, 0 = nicht warten)
          </label>
          <InputNumber
            inputId="forgejo_mergeable_wait_seconds"
            value={form.forgejo_mergeable_wait_seconds ?? 20}
            onValueChange={(e) => setForm((prev) => ({ ...prev, forgejo_mergeable_wait_seconds: e.value ?? 20 }))}
            min={0}
            max={60}
            step={5}
            style={{ width: '100%' }}
            inputStyle={{ width: '100%' }}
          />
          <small className="text-600">Direkt nach einem Push berechnet Forgejo die Mergebarkeit neu. Erst nach dieser Wartezeit meldet KIKokon einen Konflikt.</small>
        </div>
        <div className="flex align-items-start gap-2">
          <Checkbox
            inputId="release_order_check_enabled"
            checked={form.release_order_check_enabled ?? true}
            onChange={(e) => setForm((prev) => ({ ...prev, release_order_check_enabled: Boolean(e.checked) }))}
          />
          <label htmlFor="release_order_check_enabled" style={{ fontSize: '0.85rem' }}>
            <strong>Überschneidungsprüfung Stufe 3 vor „PR mergen“</strong>
            <br />
            Prüft vor der Übernahme nach <code>main</code>, ob frühere Releases im Projekt noch offen sind oder inzwischen
            andere Tasks mit gleicher Berührungsfläche nach <code>main</code> gemergt wurden.
          </label>
        </div>
        <div className="flex align-items-start gap-2">
          <Checkbox
            inputId="release_order_allow_override"
            checked={form.release_order_allow_override ?? true}
            disabled={!(form.release_order_check_enabled ?? true)}
            onChange={(e) => setForm((prev) => ({ ...prev, release_order_allow_override: Boolean(e.checked) }))}
          />
          <label htmlFor="release_order_allow_override" style={{ fontSize: '0.85rem' }}>
            <strong>Bewusste PO-Freigabe bei Stufe-3-Warnung erlauben</strong>
            <br />
            Erlaubt die vorzeitige Übernahme nach <code>main</code> mit protokollierter Pflichtbegründung (mind. 10 Zeichen).
          </label>
        </div>
      </SettingsCard>

      <SettingsCard title="Überschneidungsprüfung">
        <div className="flex align-items-start gap-2">
          <Checkbox
            inputId="overlap_check_enabled"
            checked={form.overlap_check_enabled ?? true}
            onChange={(e) => setForm((prev) => ({ ...prev, overlap_check_enabled: Boolean(e.checked) }))}
          />
          <label htmlFor="overlap_check_enabled" style={{ fontSize: '0.85rem' }}>
            <strong>Überschneidungsprüfung vor „In Arbeit“</strong>
            <br />
            Vor dem Start prüft die KI, welche Dateien und Methoden ein Task ändert, und vergleicht mit laufenden Tasks
            (nur Projekte mit Repo-Pfad).
          </label>
        </div>
        <div className="flex align-items-start gap-2">
          <Checkbox
            inputId="overlap_allow_parallel"
            checked={form.overlap_allow_parallel ?? true}
            disabled={!(form.overlap_check_enabled ?? true)}
            onChange={(e) => setForm((prev) => ({ ...prev, overlap_allow_parallel: Boolean(e.checked) }))}
          />
          <label htmlFor="overlap_allow_parallel" style={{ fontSize: '0.85rem' }}>
            <strong>„Bewusst parallel“ erlauben</strong>
            <br />
            Ohne Haken muss der PO bei Überschneidung nacheinander umsetzen oder zusammenlegen; Starten ohne Prüfung ist dann
            ebenfalls gesperrt.
          </label>
        </div>
        <div>
          <label htmlFor="overlap_doc_file_patterns" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            Überschneidung: Doku-Dateien nur als Hinweis (Dateimuster, durch Komma getrennt)
          </label>
          <InputText
            id="overlap_doc_file_patterns"
            value={form.overlap_doc_file_patterns ?? ''}
            onChange={(e) => setForm((prev) => ({ ...prev, overlap_doc_file_patterns: e.target.value }))}
            placeholder="z. B. *.md, docs/*"
            disabled={!(form.overlap_check_enabled ?? true)}
            style={{ width: '100%' }}
          />
          <small className="text-600">
            Haben zwei Tasks nur solche Dateien gemeinsam (etwa die README), blockiert das nicht. Leer = jede gemeinsame Datei zählt.
          </small>
        </div>
        <div className="flex align-items-start gap-2">
          <Checkbox
            inputId="overlap_auto_start_enabled"
            checked={form.overlap_auto_start_enabled ?? true}
            disabled={!(form.overlap_check_enabled ?? true)}
            onChange={(e) => setForm((prev) => ({ ...prev, overlap_auto_start_enabled: Boolean(e.checked) }))}
          />
          <label htmlFor="overlap_auto_start_enabled" style={{ fontSize: '0.85rem' }}>
            <strong>Prüfen und danach selbst starten</strong>
            <br />
            Wird ein Task ohne Analyse nach „In Bearbeitung“ geschoben, startet die Analyse von selbst. Bei
            konfliktfreiem Ergebnis wechselt der Task den Status, sonst bleibt er stehen und nennt den Grund.
          </label>
        </div>
        <div className="flex align-items-start gap-2">
          <Checkbox
            inputId="overlap_rework_skip_enabled"
            checked={form.overlap_rework_skip_enabled ?? true}
            disabled={!(form.overlap_check_enabled ?? true)}
            onChange={(e) => setForm((prev) => ({ ...prev, overlap_rework_skip_enabled: Boolean(e.checked) }))}
          />
          <label htmlFor="overlap_rework_skip_enabled" style={{ fontSize: '0.85rem' }}>
            <strong>Nachbesserung ohne neue Prüfung</strong>
            <br />
            Geht ein Task aus „Review“ oder „Freigegeben“ zurück nach „In Bearbeitung“, startet er ohne neue
            Überschneidungsprüfung. Fasst der Lauf weitere Dateien an, werden nur diese danach nachgeprüft.
            Blocker (nacheinander umsetzen) gelten weiter.
          </label>
        </div>
        <div className="flex align-items-start gap-2">
          <Checkbox
            inputId="overlap_partner_sync_enabled"
            checked={form.overlap_partner_sync_enabled ?? true}
            disabled={!(form.overlap_check_enabled ?? true)}
            onChange={(e) => setForm((prev) => ({ ...prev, overlap_partner_sync_enabled: Boolean(e.checked) }))}
          />
          <label htmlFor="overlap_partner_sync_enabled" style={{ fontSize: '0.85rem' }}>
            <strong>Partner nach dem Merge abgleichen</strong>
            <br />
            Wird ein Task nach main übernommen, startet bei seinen „bewusst parallel“-Partnern von selbst „Mit
            main abgleichen“ – lokal im Worktree. Gepusht wird weiterhin erst mit „Freigeben“.
          </label>
        </div>
        <div className="flex align-items-start gap-2">
          <Checkbox
            inputId="overlap_quota_fallback_enabled"
            checked={form.overlap_quota_fallback_enabled ?? true}
            disabled={!(form.overlap_check_enabled ?? true)}
            onChange={(e) => setForm((prev) => ({ ...prev, overlap_quota_fallback_enabled: Boolean(e.checked) }))}
          />
          <label htmlFor="overlap_quota_fallback_enabled" style={{ fontSize: '0.85rem' }}>
            <strong>Bei erschöpftem Kontingent anderes Modell versuchen</strong>
            <br />
            Meldet das gewählte Modell „Kontingent erschöpft“ (429), startet die Analyse einmal mit dem nächsten aktivierten
            CLI-Profil. Standardmodell: Route „Überschneidungsanalyse“ unter KI-Worker.
          </label>
        </div>
      </SettingsCard>
    </>
  );
}
