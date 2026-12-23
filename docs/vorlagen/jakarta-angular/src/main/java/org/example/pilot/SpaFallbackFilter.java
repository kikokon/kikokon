package org.example.pilot;

import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.annotation.WebFilter;
import jakarta.servlet.http.HttpFilter;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;

import java.io.IOException;
import java.net.MalformedURLException;

/**
 * Liefert für Angular-Routen (z. B. /aufgaben/42) die index.html aus.
 * Anfragen unter /api, vorhandene Dateien und Pfade mit Dateiendung laufen unverändert weiter,
 * damit API-Fehler (404, 503 …) und fehlende Assets ihren Status behalten.
 */
@WebFilter(urlPatterns = "/*")
public class SpaFallbackFilter extends HttpFilter {

    @Override
    protected void doFilter(HttpServletRequest request, HttpServletResponse response, FilterChain chain)
            throws IOException, ServletException {
        String path = request.getRequestURI().substring(request.getContextPath().length());
        if (isUiRoute(request.getMethod(), path) && !exists(path)) {
            request.getRequestDispatcher("/index.html").forward(request, response);
            return;
        }
        chain.doFilter(request, response);
    }

    private boolean exists(String path) {
        try {
            return getServletContext().getResource(path) != null;
        } catch (MalformedURLException e) {
            return false;
        }
    }

    static boolean isUiRoute(String method, String path) {
        if (!"GET".equals(method) && !"HEAD".equals(method)) {
            return false;
        }
        if (path.isEmpty() || "/".equals(path)) {
            return false;
        }
        if ("/api".equals(path) || path.startsWith("/api/")) {
            return false;
        }
        String lastSegment = path.substring(path.lastIndexOf('/') + 1);
        return !lastSegment.contains(".");
    }
}
