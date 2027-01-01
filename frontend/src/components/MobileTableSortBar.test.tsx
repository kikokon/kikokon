import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';
import { MobileTableSortBar } from './MobileTableSortBar';

const OPTIONS = [
  { label: 'Name', value: 'name' },
  { label: 'Projekte', value: 'project_count' },
];

describe('MobileTableSortBar (TW-587)', () => {
  it('zeigt die Sortierleiste nur mobil (sm:hidden) und wählt ein Sortierfeld aufsteigend', () => {
    const onChange = vi.fn();
    render(
      <PrimeReactProvider>
        <MobileTableSortBar options={OPTIONS} sortField={undefined} sortOrder={0} onChange={onChange} />
      </PrimeReactProvider>,
    );

    const bar = screen.getByTestId('mobile-table-sort-bar');
    expect(bar).toHaveClass('flex');
    expect(bar).toHaveClass('sm:hidden');
    // Ohne aktives Sortierfeld gibt es keinen Richtungs-Knopf
    expect(screen.queryByRole('button', { name: /Sortierrichtung/ })).toBeNull();

    const trigger = screen.getByRole('button', { name: 'Sortieren nach' });
    fireEvent.click(trigger);
    const opt = Array.from(document.querySelectorAll('.p-dropdown-panel .p-dropdown-item')).find(
      (el) => el.textContent?.trim() === 'Projekte',
    );
    expect(opt).toBeTruthy();
    fireEvent.click(opt as Element);

    expect(onChange).toHaveBeenCalledWith({ field: 'project_count', order: 1 });
  });

  it('kehrt die Sortierrichtung um und setzt über Standard-Sortierung zurück', () => {
    const onChange = vi.fn();
    const { rerender } = render(
      <PrimeReactProvider>
        <MobileTableSortBar options={OPTIONS} sortField="name" sortOrder={1} onChange={onChange} />
      </PrimeReactProvider>,
    );

    const toggleBtn = screen.getByRole('button', { name: /Sortierrichtung.*aufsteigend/i });
    fireEvent.click(toggleBtn);
    expect(onChange).toHaveBeenLastCalledWith({ field: 'name', order: -1 });

    rerender(
      <PrimeReactProvider>
        <MobileTableSortBar options={OPTIONS} sortField="name" sortOrder={-1} onChange={onChange} />
      </PrimeReactProvider>,
    );
    const descBtn = screen.getByRole('button', { name: /Sortierrichtung.*absteigend/i });
    fireEvent.click(descBtn);
    expect(onChange).toHaveBeenLastCalledWith({ field: 'name', order: 1 });

    fireEvent.click(screen.getByRole('button', { name: 'Sortieren nach' }));
    const resetOpt = Array.from(document.querySelectorAll('.p-dropdown-panel .p-dropdown-item')).find(
      (el) => el.textContent?.trim() === 'Standard-Sortierung',
    );
    expect(resetOpt).toBeTruthy();
    fireEvent.click(resetOpt as Element);
    expect(onChange).toHaveBeenLastCalledWith({ field: undefined, order: 0 });
  });
});
