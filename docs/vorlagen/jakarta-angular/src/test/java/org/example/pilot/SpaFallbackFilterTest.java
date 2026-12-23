package org.example.pilot;

import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

import org.junit.jupiter.api.Test;

class SpaFallbackFilterTest {

    @Test
    void uiRoutesGetIndexHtml() {
        assertTrue(SpaFallbackFilter.isUiRoute("GET", "/aufgaben"));
        assertTrue(SpaFallbackFilter.isUiRoute("GET", "/aufgaben/42"));
        assertTrue(SpaFallbackFilter.isUiRoute("HEAD", "/einstellungen/"));
        assertTrue(SpaFallbackFilter.isUiRoute("GET", "/apis"));
    }

    @Test
    void apiRequestsStayUntouched() {
        assertFalse(SpaFallbackFilter.isUiRoute("GET", "/api"));
        assertFalse(SpaFallbackFilter.isUiRoute("GET", "/api/"));
        assertFalse(SpaFallbackFilter.isUiRoute("GET", "/api/gibt-es-nicht"));
        assertFalse(SpaFallbackFilter.isUiRoute("POST", "/aufgaben"));
    }

    @Test
    void assetsAndRootAreServedDirectly() {
        assertFalse(SpaFallbackFilter.isUiRoute("GET", "/"));
        assertFalse(SpaFallbackFilter.isUiRoute("GET", "/main-ABC123.js"));
        assertFalse(SpaFallbackFilter.isUiRoute("GET", "/assets/fehlt.png"));
    }
}
