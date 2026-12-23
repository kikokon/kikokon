import { Component, OnInit, signal } from '@angular/core';
import { RouterOutlet } from '@angular/router';

/** Startseite: zeigt, ob die API unter derselben Origin (/api) antwortet. */
@Component({
  imports: [RouterOutlet],
  selector: 'app-root',
  styleUrl: './app.css',
  templateUrl: './app.html',
})
export class App implements OnInit {
  protected readonly title = signal('Jakarta-Pilot');
  protected readonly apiStatus = signal('wird geprüft …');

  async ngOnInit(): Promise<void> {
    try {
      const response = await fetch('/api/health', { headers: { Accept: 'application/json' } });
      const body = (await response.json()) as { status?: string };
      this.apiStatus.set(response.ok ? (body.status ?? 'unbekannt') : `Fehler ${response.status}`);
    } catch {
      this.apiStatus.set('nicht erreichbar');
    }
  }
}
