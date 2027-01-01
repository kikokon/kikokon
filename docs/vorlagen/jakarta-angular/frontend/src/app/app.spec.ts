import { TestBed } from '@angular/core/testing';
import { App } from './app';

describe('App', () => {
  afterEach(() => vi.unstubAllGlobals());

  async function apiStatusFor(fetchMock: () => Promise<Response>, expected: string): Promise<HTMLElement> {
    vi.stubGlobal('fetch', vi.fn(fetchMock));
    await TestBed.configureTestingModule({ imports: [App] }).compileComponents();
    const fixture = TestBed.createComponent(App);
    const page = fixture.nativeElement as HTMLElement;
    await vi.waitFor(async () => {
      await fixture.whenStable();
      expect(page.querySelector('[data-testid="api-status"]')?.textContent).toBe(expected);
    });
    return page;
  }

  it('zeigt den Status der API unter derselben Origin', async () => {
    const page = await apiStatusFor(async () => new Response(JSON.stringify({ status: 'UP' }), { status: 200 }), 'UP');
    expect(page.querySelector('h1')?.textContent).toContain('Jakarta-Pilot');
    expect(fetch).toHaveBeenCalledWith('/api/health', expect.anything());
  });

  it('zeigt API-Fehler statt eines Status', async () => {
    await apiStatusFor(async () => new Response(JSON.stringify({}), { status: 503 }), 'Fehler 503');
  });

  it('meldet eine nicht erreichbare API', async () => {
    await apiStatusFor(async () => Promise.reject(new TypeError('Failed to fetch')), 'nicht erreichbar');
  });
});
