import React from 'react';
import { Dropdown } from 'primereact/dropdown';
import { InputText } from 'primereact/inputtext';
import { Message } from 'primereact/message';
import type { DummyMode, StageRole, StageType } from '../types';
import {
  DUMMY_MODE_OPTIONS,
  isProductionStage,
  parseDummyTaskNumbers,
} from '../utils/stageDummyMode';

interface Props {
  stageType?: StageType;
  role?: StageRole;
  dummyMode: DummyMode;
  taskNumbersInput: string;
  onDummyModeChange: (next: DummyMode) => void;
  onTaskNumbersInputChange: (next: string) => void;
}

/** Wiederverwendbare Formularfelder für den Klick-Dummy-Modus (off / all / list) an Projekt- und Anwendungs-Stages. */
export const StageDummyModeFields: React.FC<Props> = ({
  stageType,
  role,
  dummyMode,
  taskNumbersInput,
  onDummyModeChange,
  onTaskNumbersInputChange,
}) => {
  const isProd = isProductionStage({ stage_type: stageType, role });
  const effectiveMode: DummyMode = isProd ? 'off' : dummyMode;
  const parsedNumbers = parseDummyTaskNumbers(taskNumbersInput);

  return (
    <div className="p-2.5 border-round surface-50 border-1 surface-border flex flex-column gap-2">
      <div>
        <label htmlFor="stage-dummy-mode" className="block text-xs font-bold mb-1">
          Klick-Dummy-Modus
        </label>
        <Dropdown
          inputId="stage-dummy-mode"
          value={effectiveMode}
          options={DUMMY_MODE_OPTIONS}
          optionLabel="label"
          optionValue="value"
          disabled={isProd}
          onChange={(e) => onDummyModeChange((e.value || 'off') as DummyMode)}
          className="w-full p-inputtext-sm"
        />
      </div>

      {isProd ? (
        <Message
          severity="info"
          className="w-full justify-content-start text-xs"
          text="Produktion: Klick-Dummy ist auf Produktions-Stages immer aus (off)."
        />
      ) : (
        effectiveMode === 'list' && (
          <div>
            <label htmlFor="stage-dummy-task-numbers" className="block text-xs font-bold mb-1">
              TW-Nummern (kommagetrennt)
            </label>
            <InputText
              id="stage-dummy-task-numbers"
              value={taskNumbersInput}
              onChange={(e) => onTaskNumbersInputChange(e.target.value)}
              placeholder="z. B. 300, 301"
              className="w-full p-inputtext-sm font-mono"
            />
            <small className="text-500 block mt-1">
              {parsedNumbers.length > 0
                ? `Aktiv für: ${parsedNumbers.map((n) => `TW-${n}`).join(', ')}`
                : 'Positive Task-Nummern ohne Präfix oder als TW-300 eingeben.'}
            </small>
          </div>
        )
      )}
    </div>
  );
};
