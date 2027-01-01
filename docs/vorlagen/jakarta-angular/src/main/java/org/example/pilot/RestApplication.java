package org.example.pilot;

import jakarta.ws.rs.ApplicationPath;
import jakarta.ws.rs.core.Application;

/** REST-API unter /api, dieselbe Origin wie die Angular-Oberfläche. */
@ApplicationPath("/api")
public class RestApplication extends Application {
}
