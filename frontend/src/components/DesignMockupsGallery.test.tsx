import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const apiMock = vi.hoisted(() => ({
  getDesignMockups: vi.fn(),
  getDesignMockup: vi.fn(),
  createDesignMockup: vi.fn(),
  generateDesignMockup: vi.fn(),
  renderDesignMockup: vi.fn(),
  deleteDesignMockup: vi.fn(),
  createDesignMockupPin: vi.fn(),
  updateDesignMockupPin: vi.fn(),
  deleteDesignMockupPin: vi.fn(),
  uploadDesignMockupImage: vi.fn(),
  getApplications: vi.fn(),
  getTasks: vi.fn(),
}));

vi.mock('../api/client', () => ({
  api: apiMock,
  ApiError: class ApiError extends Error {
    detail: string;
    constructor(_s: number, detail: string) {
      super(detail);
      this.detail = detail;
    }
  },
}));

vi.mock('../context/ToastContext', () => ({
  useNotify: () => ({
    success: vi.fn(),
    error: vi.fn(),
    info: vi.fn(),
    warn: vi.fn(),
  }),
}));

import { DesignMockupsGallery } from './DesignMockupsGallery';

const sampleMockup = {
  id: 'm-1',
  task_id: 't-1',
  task_key: 'TW-313',
  task_title: 'E-Paper Startseite',
  application_id: 'app-1',
  application_name: 'Stall-EPaper',
  design_guide_id: 'dg-1',
  design_guide_name: 'Beispiel-Guide',
  tokens_version: '1.2.0',
  title: 'Stall-Display 800x480',
  target_kind: 'epaper' as const,
  width: 800,
  height: 480,
  grayscale: true,
  html_source: '<div style="color:var(--color-fg)">21 °C</div>',
  render_status: 'ready' as const,
  render_error: '',
  ai_run_id: null,
  round: 1,
  created_by: 'morgan',
  has_image: true,
  image_url: '/api/v1/design-mockups/m-1/image',
  open_pins_count: 1,
  pins: [
    {
      id: 'p-1',
      pin_number: 1,
      x_pct: 40,
      y_pct: 50,
      message: 'Schrift größer',
      kind: 'note' as const,
      status: 'open' as const,
      author_name: 'morgan',
      comment_id: null,
      resolved_by: '',
      resolved_at: null,
      created_at: '2026-12-17T10:00:00Z',
    },
  ],
  tokens_css: ':root { --color-fg: #000000; }',
  rendered_at: '2026-12-17T10:00:00Z',
  created_at: '2026-12-17T09:59:00Z',
  updated_at: '2026-12-17T10:00:00Z',
};

describe('DesignMockupsGallery', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMock.getDesignMockups.mockResolvedValue([sampleMockup]);
    apiMock.getDesignMockup.mockResolvedValue(sampleMockup);
    apiMock.getApplications.mockResolvedValue([
      { id: 'app-1', name: 'Stall-EPaper', dummy_profile: 'IMAGES', design_guide_id: 'dg-1' },
    ]);
    apiMock.getTasks.mockResolvedValue([]);
  });

  it('zeigt Entwurfsbilder mit Zielgröße, Graustufen-Kennzeichnung und Feedback-Pins und erlaubt Pin-Anlage per Bildklick', async () => {
    apiMock.createDesignMockupPin.mockResolvedValue({
      ...sampleMockup.pins[0],
      id: 'p-2',
      pin_number: 2,
      x_pct: 50,
      y_pct: 25,
      message: 'Kontrast am Rand erhöhen',
    });

    render(<DesignMockupsGallery />);

    expect(await screen.findByText('Stall-Display 800x480')).toBeInTheDocument();
    expect(screen.getByText('800×480 px')).toBeInTheDocument();
    expect(screen.getByText('Graustufen')).toBeInTheDocument();
    expect(screen.getByText('1 offen')).toBeInTheDocument();

    fireEvent.click(screen.getByText('Stall-Display 800x480'));

    const canvas = await screen.findByTestId('mockup-pin-canvas');
    expect(screen.getByTestId('mockup-pin-marker-1')).toBeInTheDocument();

    vi.spyOn(canvas, 'getBoundingClientRect').mockReturnValue({
      left: 0,
      top: 0,
      width: 400,
      height: 200,
      right: 400,
      bottom: 200,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    });

    fireEvent.click(canvas, { clientX: 200, clientY: 50 });

    const pinInput = await screen.findByPlaceholderText(/Rückmeldung zu dieser Stelle/i);
    fireEvent.change(pinInput, { target: { value: 'Kontrast am Rand erhöhen' } });
    fireEvent.click(screen.getByRole('button', { name: /Pin speichern/i }));

    await waitFor(() =>
      expect(apiMock.createDesignMockupPin).toHaveBeenCalledWith('m-1', {
        x_pct: 50,
        y_pct: 25,
        message: 'Kontrast am Rand erhöhen',
        kind: 'note',
      })
    );
  });

  it('startet asynchrone KI-Erzeugung aus dem Design Guide', async () => {
    apiMock.generateDesignMockup.mockResolvedValue({
      ...sampleMockup,
      id: 'm-2',
      title: 'KI-Entwurf',
      render_status: 'generating',
      has_image: false,
      image_url: null,
      pins: [],
      open_pins_count: 0,
    });

    render(<DesignMockupsGallery taskId="t-1" applicationId="app-1" />);
    await screen.findByText('Stall-Display 800x480');

    fireEvent.click(screen.getByRole('button', { name: /Per KI erzeugen/i }));
    const titleInput = await screen.findByLabelText(/Titel des Entwurfsbilds/i);
    fireEvent.change(titleInput, { target: { value: 'KI-Entwurf' } });
    fireEvent.click(screen.getByRole('button', { name: /Erzeugung im Worker starten/i }));

    await waitFor(() =>
      expect(apiMock.generateDesignMockup).toHaveBeenCalledWith(
        expect.objectContaining({
          task_id: 't-1',
          application_id: 'app-1',
          title: 'KI-Entwurf',
        })
      )
    );
  });

  it('zeigt nach dem Hochladen nicht wieder den vorigen Entwurf, wenn inzwischen ein anderer offen ist (TW-863)', async () => {
    const other = { ...sampleMockup, id: 'm-2', title: 'Anderer Entwurf', pins: [] };
    apiMock.getDesignMockups.mockResolvedValue([sampleMockup, other]);
    apiMock.getDesignMockup.mockImplementation(async (id: string) => (id === 'm-2' ? other : sampleMockup));
    let finish: (value: unknown) => void = () => {};
    apiMock.uploadDesignMockupImage.mockImplementation(() => new Promise((done) => { finish = done; }));
    render(<DesignMockupsGallery taskId="t-1" />);
    fireEvent.click(await screen.findByText(sampleMockup.title));
    const dialog = await screen.findByRole('dialog');
    fireEvent.change(dialog.querySelector('input[type="file"]') as HTMLInputElement, { target: { files: [new File(['x'], 'a.png', { type: 'image/png' })] } });
    await waitFor(() => expect(apiMock.uploadDesignMockupImage).toHaveBeenCalledWith('m-1', expect.anything()));
    fireEvent.click(screen.getAllByText('Anderer Entwurf')[0]);
    await waitFor(() => expect(screen.getByRole('dialog')).toHaveTextContent('Anderer Entwurf'));
    const calls = apiMock.getDesignMockups.mock.calls.length;
    finish(sampleMockup);
    await waitFor(() => expect(apiMock.getDesignMockups.mock.calls.length).toBeGreaterThan(calls));
    expect(screen.getByRole('dialog')).toHaveTextContent('Anderer Entwurf');
  });
});
