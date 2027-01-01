import React from 'react';
import { Button } from 'primereact/button';
import { Dropdown } from 'primereact/dropdown';
import type { SortOrderValue, SortState } from '../utils/tableSort';

export interface MobileSortOption {
  label: string;
  value: string;
}

interface MobileTableSortBarProps {
  options: MobileSortOption[];
  sortField: string | undefined;
  sortOrder: SortOrderValue;
  onChange: (next: SortState) => void;
  ariaLabel?: string;
}

/**
 * TW-587: Mobile Sortierleiste für Tabellen mit `responsiveLayout="stack"`.
 * Da PrimeReact unter 576 px den Tabellenkopf ausblendet, bleibt Sortieren über dieses
 * kompakte Dropdown + Richtungs-Schalter erreichbar; ab `sm` (576 px) blendet `sm:hidden` die Leiste aus.
 */
export const MobileTableSortBar: React.FC<MobileTableSortBarProps> = ({
  options,
  sortField,
  sortOrder,
  onChange,
  ariaLabel = 'Sortieren nach',
}) => {
  const activeField = sortField || '';
  const dropdownOptions: MobileSortOption[] = [{ label: 'Standard-Sortierung', value: '' }, ...options];

  return (
    <div
      className="flex sm:hidden align-items-center gap-2 p-2 border-bottom-1 surface-border"
      data-testid="mobile-table-sort-bar"
    >
      <Dropdown
        value={activeField}
        options={dropdownOptions}
        optionLabel="label"
        optionValue="value"
        aria-label={ariaLabel}
        ariaLabel={ariaLabel}
        className="flex-1 min-w-0 p-inputtext-sm"
        onChange={(e) => {
          const nextField = String(e.value || '');
          if (!nextField) {
            onChange({ field: undefined, order: 0 });
            return;
          }
          onChange({
            field: nextField,
            order: activeField === nextField && (sortOrder === 1 || sortOrder === -1) ? sortOrder : 1,
          });
        }}
      />
      {activeField && (
        <Button
          type="button"
          size="small"
          outlined
          severity="secondary"
          icon={sortOrder === -1 ? 'pi pi-sort-amount-down' : 'pi pi-sort-amount-up-alt'}
          aria-label={
            sortOrder === -1
              ? 'Sortierrichtung: absteigend (auf aufsteigend wechseln)'
              : 'Sortierrichtung: aufsteigend (auf absteigend wechseln)'
          }
          onClick={() => onChange({ field: activeField, order: sortOrder === -1 ? 1 : -1 })}
        />
      )}
    </div>
  );
};
