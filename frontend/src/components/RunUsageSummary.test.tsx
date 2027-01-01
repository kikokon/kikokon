import { render, screen } from '@testing-library/react';
import { expect, it } from 'vitest';
import { RunUsageSummary } from './RunUsageSummary';

it('verwendet PrimeFlex-Abstände zwischen den Angaben und den umgebrochenen Zeilen', () => {
  render(<RunUsageSummary info={{}} />);
  const row = screen.getByText('Tokens gesamt:').parentElement;
  expect(row).toHaveClass('column-gap-3', 'row-gap-1');
});
