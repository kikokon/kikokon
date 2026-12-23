import '@testing-library/jest-dom';
import { configure } from '@testing-library/react';

// findBy… und waitFor geben nach 1 s auf. Auf dem Worker-Runner laufen CI-Jobs, Image-Builds und
// lokale Prüfläufe oft gleichzeitig; große Seiten (Projekte, Einstellungen) brauchen dann länger,
// bis ein Dialog steht. Die Tests prüfen dasselbe, sie warten nur länger, bevor sie aufgeben.
// Das Zeitlimit je Test (vite.config.ts, 20 s) bleibt die Obergrenze.
configure({ asyncUtilTimeout: 5000 });
